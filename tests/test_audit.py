"""The rest of the leak audit: routes, refusal literals, and what the wheel actually carries.

`test_boundary.py` proves no private reference and no undeclared import. This file proves the
three claims that a token scan cannot: the client calls only the tenant routes, it does not
hardcode the server's refusal vocabulary, and the artifact it publishes holds the client and
nothing else.
"""

from __future__ import annotations

import ast
import subprocess
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src" / "sosie"

#: Every address a tenant's client may build: the signup route, the job reads, and the contract
#: probe `/version` (which answers before a principal exists). Nothing else.
ROUTE_ALLOWLIST = {
    "/signup/",
    "/v1/whoami",
    "/v1/jobs",
    "/v1/jobs/",
    "/start",
    "/result",
    "/logs",
    "/version",
}

#: Refusal codes the *server* owns. The client renders whatever sentence it is given; it must not
#: learn this vocabulary, because a client that branches on codes becomes a second contract.
OPERATOR_PREFIX = "/v1/" + "operator"
SERVER_CODES = (
    "no_backend",
    "no_runner",
    "runner_check_failed",
    "tenant_banned",
    "tier_exceeded",
    "unknown_tier",
    "dispatch_failed",
    "no_result_store",
    "not_operator",
    "client_too_old",
    "invite_invalid",
    "no_execution_repo",
    "bundle_not_placed",
    "result_not_ready",
)


def _strings(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    ]


def _sources() -> list[Path]:
    return sorted(SRC.rglob("*.py"))


def test_the_client_addresses_only_the_tenant_routes() -> None:
    addressed = {
        literal
        for path in _sources()
        for literal in _strings(path)
        if literal.startswith("/") and literal != "/"
    }
    assert addressed, "the scan found no address at all, so a clean result would prove nothing"
    assert addressed <= ROUTE_ALLOWLIST, sorted(addressed - ROUTE_ALLOWLIST)
    assert not any(OPERATOR_PREFIX in literal for literal in addressed)


def test_the_client_does_not_hardcode_the_servers_refusal_codes() -> None:
    text = "\n".join(path.read_text(encoding="utf-8") for path in _sources())
    found = [code for code in SERVER_CODES if code in text]
    assert found == [], found


def test_the_published_wheel_carries_the_client_and_nothing_else(tmp_path) -> None:
    done = subprocess.run(
        [
            "uv",
            "build",
            "--wheel",
            "--out-dir",
            str(tmp_path),
            str(ROOT),
        ],
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert done.returncode == 0, done.stderr
    wheels = list(tmp_path.glob("*.whl"))
    assert len(wheels) == 1, wheels
    with zipfile.ZipFile(wheels[0]) as archive:
        names = archive.namelist()

    tops = {name.split("/")[0] for name in names}
    assert tops == {"sosie", "sosie-0.0.1.dist-info"}, sorted(tops)
    assert not [name for name in names if name.startswith("tests/")], "a test shipped"
    packaged = {name.split("/")[1] for name in names if name.startswith("sosie/")}
    assert "tenant_cli.py" in packaged
    assert "paths.py" in packaged
    assert "crypto.py" not in packaged, "the sealing half belongs to the private side"
