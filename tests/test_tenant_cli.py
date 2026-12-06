"""The tenant app and the shared CLI shell: the surface the public client ships.

The tenant commands are covered here through their own `register`, so each is exercised on the app
that actually exposes it.
"""

from __future__ import annotations

import sys

import pytest
import typer
from test_command_auth import _fresh
from test_command_auth import serving as _serving
from typer.testing import CliRunner

from sosie import cli_common, tenant_cli
from sosie.client import ServerError

serving = _serving
RUN = CliRunner()
JOB = "A" * 26
JOB_BODY = {
    "job": {
        "job_id": JOB,
        "status": "dispatched",
        "created_at": "2026-12-05T10:00:00Z",
        "dispatched_at": "2026-12-05T10:01:00Z",
    }
}


def test_the_tenant_app_registers_only_tenant_commands() -> None:
    names = {command.name for command in tenant_cli.app.registered_commands}
    groups = {group.name for group in tenant_cli.app.registered_groups}
    assert names == {"submit", "status", "logs", "result"}
    assert groups == {"auth"}


def test_the_tenant_entry_point_runs_the_tenant_app(monkeypatch) -> None:
    monkeypatch.setattr(sys, "argv", ["sosie", "--help"])
    with pytest.raises(SystemExit) as stopped:
        tenant_cli.main()
    assert stopped.value.code == 0


def test_the_tenant_module_runs_as_a_script(tmp_path) -> None:
    import subprocess

    done = subprocess.run(
        [sys.executable, "-m", "sosie.tenant_cli", "--help"],
        capture_output=True,
        text=True,
        timeout=60,
        cwd=tmp_path,
    )
    assert done.returncode == 0, done.stderr
    assert "auth" in done.stdout


def test_the_shared_main_turns_a_client_error_into_one_sentence(monkeypatch, capsys) -> None:
    module = _raising_module()
    monkeypatch.setattr(sys, "argv", ["sosie", "boom"])
    with pytest.raises(SystemExit) as stopped:
        cli_common.main([module], (ServerError,))
    assert stopped.value.code == 1
    captured = capsys.readouterr()
    assert "error: the server said no" in captured.err
    assert "Traceback" not in captured.err


def test_the_shared_main_keeps_the_traceback_when_it_is_asked_for(monkeypatch) -> None:
    monkeypatch.setenv("SOSIE_TRACEBACK", "1")
    monkeypatch.setattr(sys, "argv", ["sosie", "boom"])
    with pytest.raises(ServerError):
        cli_common.main([_raising_module()], (ServerError,))


def _raising_module():
    from types import ModuleType

    module = ModuleType("raising")

    def register(application: typer.Typer) -> None:
        @application.command("boom")
        def _boom() -> None:
            raise ServerError("the server said no")

    module.register = register
    return module


def test_status_on_the_tenant_app_reads_the_platform(tmp_path, monkeypatch, serving) -> None:
    url = serving(200, JOB_BODY)
    _fresh(tmp_path, monkeypatch, url.start())
    result = RUN.invoke(tenant_cli.app, ["status", JOB, "--server", url.start(), "--json"])

    assert result.exit_code == 0, result.output
    assert JOB in result.stdout
    assert url.seen[0]["path"] == "/v1/jobs/" + JOB


def test_status_adds_no_verdict_to_a_job_that_is_running(tmp_path, monkeypatch, serving) -> None:
    body = {"job": {**JOB_BODY["job"], "status": "running"}}
    url = serving(200, body)
    _fresh(tmp_path, monkeypatch, url.start())
    result = RUN.invoke(tenant_cli.app, ["status", JOB, "--server", url.start()])

    assert result.exit_code == 0, result.output
    assert result.stdout.strip() == "running"


def test_submit_dry_run_names_secrets_without_their_values(tmp_path, monkeypatch) -> None:
    job = tmp_path / "job"
    job.mkdir()
    (job / "hello.py").write_text("print('hi')\n", encoding="utf-8")
    (job / "job.yaml").write_text(
        "version: 0\nname: hello\nentry: hello.py\nsecrets: {TOKEN: secret:test/TOKEN}\n",
        encoding="utf-8",
    )
    _fresh(tmp_path, monkeypatch, "http://127.0.0.1:1")
    result = RUN.invoke(
        tenant_cli.app,
        [
            "submit",
            str(job / "job.yaml"),
            "--server",
            "http://127.0.0.1:1",
            "--dry-run",
        ],
    )

    assert result.exit_code == 0, result.output
    assert "TOKEN" in result.stdout


def test_logs_on_the_tenant_app_refuses_combined(tmp_path, monkeypatch, serving) -> None:
    url = serving(200, {"job_id": JOB, "logs": "hello"})
    _fresh(tmp_path, monkeypatch, url.start())
    refused = RUN.invoke(tenant_cli.app, ["logs", JOB, "--server", url.start(), "--combined"])
    printed = RUN.invoke(tenant_cli.app, ["logs", JOB, "--server", url.start()])

    assert refused.exit_code == 2
    assert "combined" in refused.output
    assert printed.exit_code == 0, printed.output
    assert "hello" in printed.stdout


def test_result_on_the_tenant_app_reads_the_platform(tmp_path, monkeypatch, serving) -> None:
    url = serving(
        200,
        {"job_id": JOB, "status": "done", "result": {"exit_code": 0, "stdout": "ok\n"}},
    )
    _fresh(tmp_path, monkeypatch, url.start())
    result = RUN.invoke(tenant_cli.app, ["result", JOB, "--server", url.start()])

    assert result.exit_code == 0, result.output
    assert "ok" in result.stdout


def test_submit_on_the_tenant_app_keeps_its_two_refusals(tmp_path, monkeypatch) -> None:
    _fresh(tmp_path, monkeypatch, "http://127.0.0.1:1")
    no_server = RUN.invoke(tenant_cli.app, ["submit", "examples/hello.yaml", "--dry-run"])
    wait = RUN.invoke(
        tenant_cli.app,
        ["submit", "examples/hello.yaml", "--server", "http://127.0.0.1:1", "--wait"],
    )

    assert no_server.exit_code == 2
    assert "--server" in no_server.output
    assert wait.exit_code == 2
    assert "--wait" in wait.output


def test_submit_on_the_tenant_app_describes_a_dry_run(tmp_path, monkeypatch) -> None:
    _fresh(tmp_path, monkeypatch, "http://127.0.0.1:1")
    result = RUN.invoke(
        tenant_cli.app,
        [
            "submit",
            "examples/hello.yaml",
            "--server",
            "http://127.0.0.1:1",
            "--dry-run",
        ],
    )

    assert result.exit_code == 0, result.output
    assert "would submit to http://127.0.0.1:1" in result.stdout
    assert "nothing was sent" in result.stdout


def test_a_tenant_command_reports_a_server_it_cannot_reach(tmp_path, monkeypatch) -> None:
    _fresh(tmp_path, monkeypatch, "http://127.0.0.1:1")
    result = RUN.invoke(tenant_cli.app, ["status", JOB, "--server", "http://127.0.0.1:1"])

    assert result.exit_code == 1
    assert "error: " in result.output
