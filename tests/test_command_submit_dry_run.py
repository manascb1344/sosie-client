"""`submit --dry-run` prints what would go and changes nothing.

The second half is the one worth proving: every test here points the server at a port nothing
listens on, so a dry run that built a client or read a token would fail loudly rather than quietly
doing something.
"""

from __future__ import annotations

import json

from typer.testing import CliRunner

from sosie.tenant_cli import app

RUN = CliRunner()
DEAD = "http://127.0.0.1:1"
MANIFEST = "version: 0\nname: hello\nentry: hello.py\n"


def _project(tmp_path):
    root = tmp_path / "project"
    root.mkdir(parents=True, exist_ok=True)
    (root / "hello.py").write_text("print(42)\n", encoding="utf-8")
    path = root / "job.yaml"
    path.write_text(MANIFEST, encoding="utf-8")
    return path


def test_a_dry_run_reports_what_would_go_without_a_server(tmp_path, monkeypatch) -> None:
    """The dead address is the evidence: nothing was contacted, and nothing needed a token."""
    monkeypatch.setenv("SOSIE_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("SOSIE_TENANT_TOKEN", raising=False)
    result = RUN.invoke(
        app,
        ["submit", str(_project(tmp_path)), "--server", DEAD, "--dry-run", "--json"],
    )

    assert result.exit_code == 0, result.output
    body = json.loads(result.stdout)
    assert body["server"] == DEAD
    assert body["manifest"]["name"] == "hello"
    assert body["files"] == 2, "hello.py and the manifest itself: both are inputs the job gets"
    assert body["secrets"] == []


def test_a_dry_run_without_a_server_is_a_usage_error(tmp_path, monkeypatch) -> None:
    """Describing a submission without saying where it goes is an ambiguous request, not a default.

    Refusing is better than quietly doing nothing on a path that never read the flag.
    """
    monkeypatch.setenv("SOSIE_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("SOSIE_TENANT_TOKEN", raising=False)
    result = RUN.invoke(app, ["submit", str(_project(tmp_path)), "--dry-run"])

    assert result.exit_code == 2, result.output
    assert result.stdout == ""
    assert "--dry-run needs --server" in result.stderr


def test_a_dry_run_names_the_files_it_would_send(tmp_path, monkeypatch) -> None:
    """A count is not a list, and the row asks what would go: the names are what answers it."""
    monkeypatch.setenv("SOSIE_HOME", str(tmp_path / "home"))
    result = RUN.invoke(
        app,
        ["submit", str(_project(tmp_path)), "--server", DEAD, "--dry-run", "--json"],
    )

    assert result.exit_code == 0, result.output
    body = json.loads(result.stdout)
    assert body["files"] == len(body["file_names"])
    assert sorted(body["file_names"]) == ["hello.py", "job.yaml"]


def test_a_dry_run_without_json_is_a_sentence_not_a_document(tmp_path, monkeypatch) -> None:
    """`--json` is for machines, so the default has to be readable by a person."""
    monkeypatch.setenv("SOSIE_HOME", str(tmp_path / "home"))
    result = RUN.invoke(app, ["submit", str(_project(tmp_path)), "--server", DEAD, "--dry-run"])

    assert result.exit_code == 0, result.output
    assert not result.stdout.lstrip().startswith("{"), "the default is not a JSON document"
    assert "would submit to " + DEAD in result.stdout
    assert "hello.py" in result.stdout and "job.yaml" in result.stdout
    assert "nothing was sent" in result.stdout


def test_a_dry_run_with_secrets_names_them_and_carries_no_value(tmp_path, monkeypatch) -> None:
    """The names are the whole report: a value would mean the dry run resolved something.

    Nothing here may fetch the secret - the reference is unresolvable on this machine, and the dry
    run is required to succeed anyway, because a preview that needed a live secret store would be a
    preview nobody without one could run.
    """
    monkeypatch.setenv("SOSIE_HOME", str(tmp_path / "home"))
    path = _project(tmp_path)
    path.write_text(
        MANIFEST + "secrets: { API_TOKEN: secret:default/API_TOKEN }\n",
        encoding="utf-8",
    )
    result = RUN.invoke(app, ["submit", str(path), "--server", DEAD, "--dry-run", "--json"])

    assert result.exit_code == 0, result.output
    body = json.loads(result.stdout)
    assert body["secrets"] == ["API_TOKEN"], "the name, which is what a tenant may read"
    assert "secret:default/API_TOKEN" in json.dumps(body["manifest"]), "the reference, not a value"


def test_a_manifest_that_does_not_load_is_still_refused_by_a_dry_run(tmp_path, monkeypatch) -> None:
    """Changing nothing does not mean checking nothing: a dry run that cannot compile says so."""
    monkeypatch.setenv("SOSIE_HOME", str(tmp_path / "home"))
    broken = tmp_path / "broken.yaml"
    broken.write_text("this: [is not: a manifest\n", encoding="utf-8")
    result = RUN.invoke(app, ["submit", str(broken), "--server", DEAD, "--dry-run"])

    assert result.exit_code == 2, result.output
    assert result.stdout == ""
