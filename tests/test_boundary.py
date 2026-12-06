"""The boundary, as a property of this tree: the client imports nothing from a server.

This file is the scan the audit needs. It reads every file in the repository (its own file
excepted, since it must spell the tokens it looks for), so a private reference cannot arrive
unnoticed through a README, a workflow or the lockfile.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src" / "sosie"

ALLOWED_THIRD_PARTY = {"typer", "yaml", "httpx"}

FORBIDDEN = (
    "data-refresh",
    "manascb1344/sosie",
    "_CHANNEL",
    "bootstrap.sh",
    "exec.py",
    "owner.age",
    "owner.pub",
    "at-rest.key",
    "runner.key",
    "/v1/operator",
    "SOSIE_SERVER_",
)

#: The one SOSIE_SERVER_ name the client may use: its own deployment address.
EXEMPT = "SOSIE_SERVER_URL"


def _tokens_in(text: str) -> list[str]:
    text = text.replace(EXEMPT, "")
    return [token for token in FORBIDDEN if token in text]


def _imports(tree: ast.Module) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            found.add(node.module.split(".")[0])
    return found


def _modules() -> list[Path]:
    return sorted(SRC.rglob("*.py"))


def _files() -> list[Path]:
    return sorted(
        path
        for path in ROOT.rglob("*")
        if path.is_file()
        and ".git" not in path.parts
        and ".venv" not in path.parts
        and "__pycache__" not in path.parts
        and path.name != Path(__file__).name
    )


def test_the_scan_reads_the_whole_tree() -> None:
    """A scan over nothing reports clean, which is why this is its own assertion."""
    names = {path.name for path in _files()}
    assert "pyproject.toml" in names
    assert "client.py" in names
    assert len(_modules()) >= 15


def test_the_client_imports_only_stdlib_and_declared_dependencies() -> None:
    allowed = set(sys.stdlib_module_names) | ALLOWED_THIRD_PARTY | {"sosie"}
    offenders = {
        path.name: sorted(_imports(ast.parse(path.read_text(encoding="utf-8"))) - allowed)
        for path in _modules()
    }
    assert not {name: extra for name, extra in offenders.items() if extra}, offenders


def test_no_private_reference_in_the_tree() -> None:
    hits: list[tuple[str, str]] = []
    for path in _files():
        text = path.read_text(encoding="utf-8", errors="replace")
        hits += [(str(path.relative_to(ROOT)), token) for token in _tokens_in(text)]
    assert hits == []


def test_the_scan_fires_on_a_seeded_string() -> None:
    """The negative control: without it, a clean result proves nothing."""
    assert _tokens_in("a data-refresh box") == ["data-refresh"]
    assert _tokens_in("the SOSIE_SERVER_URL variable") == []
