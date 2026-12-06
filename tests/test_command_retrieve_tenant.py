"""The tenant's `logs` and `result`.

Both are reads, so what is worth pinning is the stream split: the job's own output is the data and
goes to stdout untouched, while everything the command says - an exit code, a file list, a
refusal - goes to stderr. A script pipes one and reads the other; a test that looked at combined
output would pass with either one on the wrong stream.
"""

from __future__ import annotations

import base64
import json
from typing import Any

from test_command_auth import serving as _serving
from typer.testing import CliRunner

from sosie import pager
from sosie.tenant_cli import app

serving = _serving
RUN = CliRunner()

LOG = "job 1: first line\njob 1: second line\n"
BODY: dict[str, Any] = {
    "stdout": "hello from the job\n",
    "stderr": "a warning the job wrote\n",
    "exit_code": 3,
    "files": {"report.txt": base64.b64encode(b"report-bytes").decode()},
}


def _fresh(tmp_path, monkeypatch, url: str) -> None:
    monkeypatch.setenv("SOSIE_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("SOSIE_TENANT_TOKEN", "tok-1")
    monkeypatch.setenv("SOSIE_SERVER_URL", url)


def test_the_log_goes_to_stdout_verbatim(tmp_path, monkeypatch, serving) -> None:
    """The platform's log is the data: a pipeline consumes it and sees nothing else."""
    server = serving(200, {"logs": LOG})
    _fresh(tmp_path, monkeypatch, server.start())
    result = RUN.invoke(app, ["logs", "JOB1", "--server", server.start()])

    assert result.exit_code == 0, result.output
    assert result.stdout == LOG
    assert server.seen[0]["path"] == "/v1/jobs/JOB1/logs"


def test_the_log_is_handed_to_the_pager_rather_than_printed_directly(
    tmp_path, monkeypatch, serving
) -> None:
    """The wiring, which no other test here can see.

    A `CliRunner`'s stdout is not a terminal, so `logs` behaves identically whether it calls the
    pager or writes the text itself - reverting that call site would leave every other test green.
    This is the one that would not.
    """
    server = serving(200, {"logs": LOG})
    _fresh(tmp_path, monkeypatch, server.start())
    handed = []
    monkeypatch.setattr(pager, "write", lambda text, **kw: handed.append(text))

    result = RUN.invoke(app, ["logs", "JOB1", "--server", server.start()])

    assert result.exit_code == 0, result.output
    assert handed == [LOG], "offered to the pager, which decides whether to page it"


def test_the_result_stdout_is_handed_to_the_pager_too(tmp_path, monkeypatch, serving) -> None:
    server = serving(200, {"result": BODY})
    _fresh(tmp_path, monkeypatch, server.start())
    handed = []
    monkeypatch.setattr(pager, "write", lambda text, **kw: handed.append(text))

    result = RUN.invoke(app, ["result", "JOB1", "--server", server.start()])

    assert result.exit_code == 0, result.output
    assert handed == ["hello from the job\n"], "the job's stdout, and only it"


def test_the_log_can_be_wrapped_without_being_touched(tmp_path, monkeypatch, serving) -> None:
    """`--json` adds a document around the log; it does not re-render the log itself."""
    server = serving(200, {"logs": LOG})
    _fresh(tmp_path, monkeypatch, server.start())
    result = RUN.invoke(app, ["logs", "JOB1", "--server", server.start(), "--json"])

    assert json.loads(result.stdout)["logs"] == LOG


def test_the_result_body_keeps_the_job_output_on_stdout_and_the_rest_on_stderr(
    tmp_path, monkeypatch, serving
) -> None:
    """Two streams, two jobs: the job's stdout is data, and the exit code is a message."""
    server = serving(200, {"result": BODY})
    _fresh(tmp_path, monkeypatch, server.start())
    result = RUN.invoke(app, ["result", "JOB1", "--server", server.start()])

    assert result.exit_code == 0, result.output
    assert result.stdout == BODY["stdout"], "the job's own stdout, exactly"
    assert BODY["stderr"] in result.stderr
    assert "exit 3" in result.stderr
    assert "report.txt" in result.stderr, "and the file it declared, by name and size"
    assert "report-bytes" not in result.stdout + result.stderr, "not its bytes, unless asked"


def test_the_result_can_carry_its_files_as_json(tmp_path, monkeypatch, serving) -> None:
    """`--json` is where the declared files belong: whole, and only when asked for."""
    server = serving(200, {"result": BODY})
    _fresh(tmp_path, monkeypatch, server.start())
    result = RUN.invoke(app, ["result", "JOB1", "--server", server.start(), "--json"])

    body = json.loads(result.stdout)
    assert base64.b64decode(body["files"]["report.txt"]) == b"report-bytes"
    assert body["exit_code"] == 3


def test_result_without_a_server_is_a_usage_error(tmp_path, monkeypatch) -> None:
    """The local flow keeps its result in the run dir: a malformed invocation, not a read."""
    _fresh(tmp_path, monkeypatch, "")
    monkeypatch.delenv("SOSIE_SERVER_URL", raising=False)
    result = RUN.invoke(app, ["result", "JOB1"])

    assert result.exit_code == 2
    assert result.stdout == ""
    assert "--server" in result.output


def test_combined_with_a_server_is_refused(tmp_path, monkeypatch, serving) -> None:
    """The platform keeps one stream, so --combined has no meaning there - and silence would lie."""
    _fresh(tmp_path, monkeypatch, serving(200, {"logs": LOG}).start())
    result = RUN.invoke(app, ["logs", "JOB1", "--server", "http://127.0.0.1:1", "--combined"])

    assert result.exit_code == 2, result.output
    assert result.stdout == ""
    assert "--combined is the local run dir" in result.stderr


def test_a_refused_retrieve_is_one_sentence(tmp_path, monkeypatch, serving) -> None:
    """A token that no longer works reads the same here as everywhere else in the tenant CLI."""
    refusal = {"error": {"code": "unauthorized", "message": "a valid tenant token is required"}}
    server = serving(401, refusal)
    _fresh(tmp_path, monkeypatch, server.start())
    for command in ("logs", "result"):
        result = RUN.invoke(app, [command, "JOB1", "--server", server.start()])

        assert result.exit_code == 1, result.output
        assert result.stdout == "", command + " wrote half a document on a refusal"
        assert "not authorised" in result.stderr
