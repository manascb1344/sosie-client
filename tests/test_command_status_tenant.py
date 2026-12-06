"""`sosie status --server`, the tenant path.

The central case is a negative one - a job that is stalled or lost must say so rather than
appearing to run forever - so each test pairs a verdict with the case that must *not* produce it.
Without the last, "always say stalled" would pass.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

from test_command_auth import serving as _serving
from typer.testing import CliRunner

from sosie.tenant_cli import app

serving = _serving
RUN = CliRunner()
STAMP = "%Y-%m-%dT%H:%M:%SZ"


def _ago(hours: float) -> str:
    """When that many hours ago, in the shape a platform actually sends.

    `_job_body` answers with `datetime.isoformat()`, not the store's `%Y-%m-%dT%H:%M:%SZ`. These
    tests used the store's shape at first, which left the verdict dead on the real surface while
    every test here passed - the body was one the server never sends.
    """
    return (datetime.now(UTC) - timedelta(hours=hours)).isoformat()


def _fresh(tmp_path, monkeypatch, url: str) -> None:
    monkeypatch.setenv("SOSIE_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("SOSIE_TENANT_TOKEN", "tok-1")
    monkeypatch.setenv("SOSIE_SERVER_URL", url)


def _job(**over) -> dict:
    base = {"job_id": "JOB1", "status": "dispatched", "created_at": _ago(8)}
    return {**base, **over}


def test_a_lost_job_says_so_rather_than_running_forever(tmp_path, monkeypatch, serving) -> None:
    """A terminal state the platform recorded is reported as terminal, not as a wait."""
    server = serving(200, {"job": _job(status="lost")})
    _fresh(tmp_path, monkeypatch, server.start())
    result = RUN.invoke(app, ["status", "JOB1", "--server", server.start()])

    assert result.exit_code == 0, result.output
    assert "lost" in result.stdout
    assert "not running" in result.stdout


def test_a_job_past_its_runner_cap_is_reported_as_stalled(tmp_path, monkeypatch, serving) -> None:
    """Dispatched, but longer than any run may last: that is stalled, and the age says why."""
    server = serving(200, {"job": _job(dispatched_at=_ago(7.5))})
    _fresh(tmp_path, monkeypatch, server.start())
    result = RUN.invoke(app, ["status", "JOB1", "--server", server.start(), "--json"])

    assert result.exit_code == 0, result.output
    body = json.loads(result.stdout)
    assert body["status"] == "dispatched"
    assert body["note"] == "dispatched 7h ago and still not finished"


def test_a_job_nothing_has_started_says_so_too(tmp_path, monkeypatch, serving) -> None:
    """A queued job is the one that looks like it runs for ever."""
    server = serving(200, {"job": {"job_id": "JOB1", "status": "queued", "created_at": _ago(9)}})
    _fresh(tmp_path, monkeypatch, server.start())
    result = RUN.invoke(app, ["status", "JOB1", "--server", server.start()])

    assert result.exit_code == 0, result.output
    assert "nothing has started this job in 9h" in result.stdout


def test_a_freshly_queued_job_is_just_queued(tmp_path, monkeypatch, serving) -> None:
    """The control again: waiting is normal, and only an old wait is news."""
    server = serving(200, {"job": {"job_id": "JOB1", "status": "queued", "created_at": _ago(0.2)}})
    _fresh(tmp_path, monkeypatch, server.start())
    result = RUN.invoke(app, ["status", "JOB1", "--server", server.start()])

    assert result.stdout.strip() == "queued"


def test_a_recently_dispatched_job_is_not_called_stalled(tmp_path, monkeypatch, serving) -> None:
    """The control: without this, a status command that always shouted 'stalled' would pass."""
    server = serving(200, {"job": _job(dispatched_at=_ago(0.25))})
    _fresh(tmp_path, monkeypatch, server.start())
    result = RUN.invoke(app, ["status", "JOB1", "--server", server.start()])

    assert result.exit_code == 0, result.output
    assert result.stdout.strip() == "dispatched", "a job inside its cap is simply running"


def test_a_stopped_job_is_terminal_too(tmp_path, monkeypatch, serving) -> None:
    """The kill switch's own terminal state: a stopped job is not one to wait on either."""
    server = serving(200, {"job": _job(status="stopped")})
    _fresh(tmp_path, monkeypatch, server.start())
    result = RUN.invoke(app, ["status", "JOB1", "--server", server.start()])

    assert result.exit_code == 0, result.output
    assert "this job is stopped, not running" in result.stdout


def test_a_stamp_this_command_cannot_read_does_not_invent_a_stall(
    tmp_path, monkeypatch, serving
) -> None:
    """An unreadable timestamp is a fact this command lacks, not a reason to shout stalled."""
    server = serving(200, {"job": _job(dispatched_at="not-a-stamp")})
    _fresh(tmp_path, monkeypatch, server.start())
    result = RUN.invoke(app, ["status", "JOB1", "--server", server.start()])

    assert result.exit_code == 0, result.output
    assert result.stdout.strip() == "dispatched"


def test_a_done_job_carries_no_verdict_at_all(tmp_path, monkeypatch, serving) -> None:
    """The success case must stay quiet, or the verdict stops meaning anything."""
    server = serving(200, {"job": _job(status="done", exit_code=0)})
    _fresh(tmp_path, monkeypatch, server.start())
    result = RUN.invoke(app, ["status", "JOB1", "--server", server.start()])

    assert result.stdout.strip() == "done"


def test_a_bare_status_with_a_server_is_a_usage_error(tmp_path, monkeypatch, serving) -> None:
    """The recent-jobs list is the local store's, so asking for it here is malformed, not empty."""
    _fresh(tmp_path, monkeypatch, serving(200, {}).start())
    result = RUN.invoke(app, ["status", "--server", "http://127.0.0.1:1"])

    assert result.exit_code == 2
    assert result.stdout == ""
    assert "job_id" in result.output, "the usage error names the missing argument"
