"""The rest of the leak audit: routes, repo URLs, file types, pushed history, and the wheel.

`test_boundary.py` proves no private reference and no undeclared import in the working tree. This
file proves the claims a token scan of the tree cannot: the client calls only the tenant routes, it
does not hardcode the server's refusal vocabulary, every repository URL it spells is one it may,
the pushed tree holds only allowlisted file types, the whole pushed history is clean, and the
artifact it publishes holds the client and nothing else.
"""

from __future__ import annotations

import ast
import re
import subprocess
import zipfile
from pathlib import Path

from test_boundary import FORBIDDEN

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

#: The repositories this client may name in a URL: its own, and nobody's else. The private source
#: repository is not here on purpose - it must never be spelled anywhere in this tree. Built from
#: pieces so this file does not itself trip the tree scan it lives beside.
REPO_URL_ALLOWLIST = {
    "manascb1344/" + "sosie-client",
}

#: Private tokens a pushed commit must never carry - the same list the tree scan uses, imported so
#: the two cannot drift.
FORBIDDEN_HISTORY = FORBIDDEN

#: A repository reference in any of the forms a README, a lockfile or a workflow can carry.
_REPO_URL = re.compile(
    r"(?:github\.com[/:]|git@github\.com:)([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?(?=[/\s\"'#)]|$)"
)

#: What kind of file the pushed tree may hold. A binary leak would pass a text token scan by being
#: unreadable, so the audit names the shapes the tree is allowed to contain: a new kind of file is a
#: decision, not a default. Names without a suffix are listed whole.
ALLOWED_FILE_NAMES = {".gitignore", "LICENSE"}
ALLOWED_FILE_SUFFIXES = {".py", ".md", ".toml", ".yml", ".yaml", ".lock"}

#: The exact pushed tree, path by path. A new file is a deliberate edit here, not a silent arrival:
#: the tree scan beside this one reads the working checkout, which also holds ignored build output,
#: so this is the only assertion of what is actually pushed. Sorted, and kept sorted by the test.
EXPECTED_TRACKED_FILES = [
    ".github/workflows/ci.yml",
    ".github/workflows/publish.yml",
    ".gitignore",
    "LICENSE",
    "README.md",
    "examples/hello.py",
    "examples/hello.yaml",
    "pyproject.toml",
    "src/sosie/__init__.py",
    "src/sosie/cli_common.py",
    "src/sosie/cli_context.py",
    "src/sosie/client.py",
    "src/sosie/commands/__init__.py",
    "src/sosie/commands/auth.py",
    "src/sosie/commands/result.py",
    "src/sosie/commands/tenant_logs.py",
    "src/sosie/commands/tenant_status.py",
    "src/sosie/commands/tenant_submit.py",
    "src/sosie/compiler.py",
    "src/sosie/manifest.py",
    "src/sosie/pager.py",
    "src/sosie/paths.py",
    "src/sosie/refs.py",
    "src/sosie/tenant_cli.py",
    "src/sosie/verbosity.py",
    "tests/test_audit.py",
    "tests/test_boundary.py",
    "tests/test_client.py",
    "tests/test_client_contract.py",
    "tests/test_command_auth.py",
    "tests/test_command_retrieve_tenant.py",
    "tests/test_command_status_tenant.py",
    "tests/test_command_submit_dry_run.py",
    "tests/test_command_submit_secrets.py",
    "tests/test_command_submit_tenant.py",
    "tests/test_compiler.py",
    "tests/test_manifest.py",
    "tests/test_pager.py",
    "tests/test_refs.py",
    "tests/test_tenant_cli.py",
    "uv.lock",
]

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


def _files() -> list[Path]:
    return sorted(
        path
        for path in ROOT.rglob("*")
        if path.is_file()
        and ".git" not in path.parts
        and ".venv" not in path.parts
        and "__pycache__" not in path.parts
        and path.name not in {"test_boundary.py", "test_audit.py"}
    )


def _disallowed_file_types(paths: list[str]) -> list[str]:
    disallowed: list[str] = []
    for path in paths:
        if Path(path).name in ALLOWED_FILE_NAMES:
            continue
        if Path(path).suffix not in ALLOWED_FILE_SUFFIXES:
            disallowed.append(path)
    return disallowed


def _tracked_files() -> list[str]:
    """The files the pushed tree holds - not the working checkout's ignored build output."""
    listed = subprocess.run(
        ["git", "ls-files"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    return [line for line in listed.stdout.splitlines() if line]


def _tree_drift(tracked: list[str], expected: list[str]) -> list[str]:
    """What is in one tree and not the other, in both directions, as one sorted list."""
    return sorted(set(tracked) ^ set(expected))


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


def test_every_repository_url_in_the_tree_is_one_the_client_may_name() -> None:
    """A repo URL is how a README or a lockfile leaks where the code really lives."""
    named = {
        match
        for path in _files()
        for match in _REPO_URL.findall(path.read_text(encoding="utf-8", errors="replace"))
    }
    assert named <= REPO_URL_ALLOWLIST, sorted(named - REPO_URL_ALLOWLIST)


def test_the_repo_url_scan_fires_on_a_private_repository() -> None:
    """The negative control: the scan must find a URL it is meant to refuse."""
    private = "manascb1344/" + "so" + "sie"
    assert set(_REPO_URL.findall("see https://github.com/" + private + " for details")) == {private}
    own = next(iter(REPO_URL_ALLOWLIST))
    assert set(_REPO_URL.findall("git@github.com:" + own + ".git")) == {own}


def test_the_tree_holds_only_allowlisted_file_types() -> None:
    """CLT-21: a key, an archive or a database file must not ride along in the pushed tree."""
    tracked = _tracked_files()
    assert tracked, "an empty tree would make this pass vacuously"
    assert _disallowed_file_types(tracked) == []


def test_the_file_type_scan_fires_on_a_disallowed_file() -> None:
    """The negative control: an ordinary tree passes, a disallowed file is reported."""
    assert _disallowed_file_types(["src/sosie/client.py", "README.md", "LICENSE"]) == []
    assert _disallowed_file_types(["secrets.env"]) == ["secrets.env"]
    assert _disallowed_file_types(["bundle.tar", "job.json", "key.pem"]) == [
        "bundle.tar",
        "job.json",
        "key.pem",
    ]


def test_the_pushed_tree_is_exactly_the_audited_one() -> None:
    """CLT-21: exact tree - what is pushed is what the audit names, no more and no less."""
    tracked = _tracked_files()
    assert tracked, "an empty tree would make this pass vacuously"
    assert tracked == sorted(EXPECTED_TRACKED_FILES), _tree_drift(tracked, EXPECTED_TRACKED_FILES)


def test_the_exact_tree_scan_fires_on_an_added_and_a_missing_file() -> None:
    """The negative control: both directions of drift are reported, and a matching tree is not."""
    expected = ["LICENSE", "src/sosie/client.py"]
    assert _tree_drift(expected, expected) == []
    assert _tree_drift([*expected, "secrets.env"], expected) == ["secrets.env"]
    assert _tree_drift(expected[:1], expected) == ["src/sosie/client.py"]


def test_no_pushed_commit_carries_a_private_reference() -> None:
    """CLT-22: the audit covers all pushed history, not just the working tree.

    Each commit's whole tree is read through `git grep`, with the same forbidden tokens as
    `test_boundary.py`, except its own test file which must spell them. CI checks out shallow, so a
    shallow clone is deepened to full history first rather than trusted or skipped: a check that
    skips in CI proves nothing.
    """
    shallow = subprocess.run(
        ["git", "rev-parse", "--is-shallow-repository"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    if shallow.stdout.strip() == "true":
        subprocess.run(
            ["git", "fetch", "--unshallow", "--quiet"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=True,
            timeout=300,
        )
    commits = subprocess.run(
        ["git", "rev-list", "HEAD"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    ).stdout.split()
    assert commits, "no history to scan would make this pass vacuously"
    exempt = "SOSIE_" + "SERVER_URL"
    for token in FORBIDDEN_HISTORY:
        hits = subprocess.run(
            ["git", "grep", "-n", "-F", token, *commits, "--", ".", ":!tests/test_boundary.py"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=300,
        )
        offending = [
            line
            for line in hits.stdout.splitlines()
            if token + "URL" != exempt or exempt not in line
        ]
        assert offending == [], token + " appears in history:\n" + "\n".join(offending)


def test_the_history_scan_can_fire() -> None:
    """The negative control: the same `git grep` finds a token that is really in a commit."""
    seed = FORBIDDEN[0]
    hit = subprocess.run(
        ["git", "grep", "-n", "-F", seed, "HEAD", "--", "tests/test_boundary.py"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert hit.stdout, "the scan must find a token that is really there"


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
