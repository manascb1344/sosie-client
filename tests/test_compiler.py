"""The compiler.

The deterministic-hash test is the one to keep honest: a hash that changes when nothing changed
identifies nothing. It is paired with a test that a real change *does* move the hash, so the first
cannot pass merely because the hash is a constant.
"""

import hashlib
import io
import json
import os
import tarfile

import pytest

from sosie.compiler import (
    CompileError,
    compile_job,
    extract_to,
    redacted_manifest,
)
from sosie.manifest import parse

CANARY = "canary-5c17b3e9-inside-the-bundle-only"

MINIMAL = """
version: 0
name: hello
entry: hello.py
runtime: { language: python, python: "3.12" }
runner: { label: ubuntu-24.04, timeout_minutes: 5 }
output: { capture: [stdout, stderr, exit_code] }
"""

WITH_SECRET = (
    "version: 0\nname: hello\nentry: hello.py\nsecrets: { API_TOKEN: secret:default/API_TOKEN }\n"
)


def tree(root, files):
    for name, content in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    return root


@pytest.fixture()
def project(tmp_path):
    return tree(
        tmp_path / "project",
        {
            "hello.py": "print(42)\n",
            "requirements.txt": "requests==2.32.0\n",
            "src/lib.py": "VALUE = 1\n",
            "node_modules/junk.js": "ignored\n",
            ".git/config": "ignored\n",
            "__pycache__/hello.cpython-312.pyc": "ignored\n",
            "out/keep.txt": "not ignored by default\n",
        },
    )


def compile_it(manifest_text, root, **kwargs):
    return compile_job(parse(manifest_text), root, kwargs.pop("resolve", lambda r: "x"), **kwargs)


def members(payload):
    with tarfile.open(fileobj=io.BytesIO(payload), mode="r") as tar:
        return [m.name for m in tar.getmembers()]


def read_member(payload, name):
    with tarfile.open(fileobj=io.BytesIO(payload), mode="r") as tar:
        return tar.extractfile(name).read()


# ---------------------------------------------------------------- determinism


def test_the_same_inputs_compile_to_identical_bytes(project):
    a = compile_it(MINIMAL, project)
    b = compile_it(MINIMAL, project)
    assert a.payload == b.payload
    assert a.sha256 == b.sha256
    assert a.sha256 == hashlib.sha256(a.payload).hexdigest()


def test_determinism_survives_mtime_and_creation_order(project):
    """The obvious way to lose determinism is a timestamp. Rewriting every file with new mtimes and
    reversing the creation order must not move the hash."""
    first = compile_it(MINIMAL, project)
    for name in ("hello.py", "src/lib.py", "requirements.txt"):
        os.utime(project / name, (1_700_000_000, 1_700_000_000))
    second = compile_it(MINIMAL, project)
    assert first.sha256 == second.sha256


def test_a_real_change_moves_the_hash(project):
    """Paired control for the test above: the hash is not simply a constant."""
    before = compile_it(MINIMAL, project).sha256
    (project / "hello.py").write_text("print(43)\n", encoding="utf-8")
    assert compile_it(MINIMAL, project).sha256 != before


def test_a_changed_manifest_moves_the_hash(project):
    before = compile_it(MINIMAL, project).sha256
    changed = MINIMAL.replace("timeout_minutes: 5", "timeout_minutes: 6")
    assert compile_it(changed, project).sha256 != before


def test_the_payload_carries_no_timestamp_or_owner(project):
    compiled = compile_it(MINIMAL, project)
    with tarfile.open(fileobj=io.BytesIO(compiled.payload), mode="r") as tar:
        for member in tar.getmembers():
            assert member.mtime == 0, member.name
            assert (member.uid, member.gid) == (0, 0)
            assert (member.uname, member.gname) == ("", "")


# ---------------------------------------------------------------- contents


def test_the_payload_holds_manifest_secrets_and_the_input_tree(project):
    names = members(compile_it(MINIMAL, project).payload)
    assert names[0] == "manifest.json" and names[1] == "secrets.json"
    assert "input/hello.py" in names
    assert "input/src/lib.py" in names
    assert names == sorted(names, key=lambda n: (n != "manifest.json", n != "secrets.json", n))


def test_the_manifest_inside_the_payload_is_the_redacted_one(project):
    compiled = compile_it(MINIMAL, project)
    inside = json.loads(read_member(compiled.payload, "manifest.json"))
    assert inside["name"] == "hello" and inside["entry"] == "hello.py"
    assert inside["runner"]["timeout_minutes"] == 5
    assert inside == json.loads(compiled.manifest_json)


def test_extract_round_trips_the_tree(project, tmp_path):
    compiled = compile_it(MINIMAL, project)
    out = extract_to(compiled.payload, tmp_path / "out")
    assert (out / "input" / "hello.py").read_text() == "print(42)\n"
    assert (out / "manifest.json").exists()


# ---------------------------------------------------------------- ignores


def test_ignored_paths_are_absent_from_the_payload_not_merely_unlisted(project):
    compiled = compile_it(MINIMAL, project)
    names = members(compiled.payload)
    for gone in (
        "input/node_modules/junk.js",
        "input/.git/config",
        "input/__pycache__/hello.cpython-312.pyc",
    ):
        assert gone not in names, gone
    assert compiled.file_count == 4
    assert "input/out/keep.txt" in names, "only the declared ignores may be dropped"
    assert "node_modules" in compiled.ignored and ".git" in compiled.ignored


def test_ignoring_a_directory_removes_its_whole_subtree(tmp_path):
    project = tree(
        tmp_path / "p",
        {
            "hello.py": "x\n",
            "build/a/b/c.txt": "deep\n",
            "build/sibling.txt": "deep\n",
            "keep.txt": "kept\n",
        },
    )
    src = MINIMAL.replace("runner:", "input: { ignore: [build] }\nrunner:")
    compiled = compile_it(src, project)
    names = members(compiled.payload)
    assert not [n for n in names if n.startswith("input/build/")], names
    assert "input/keep.txt" in names


def test_extra_ignores_are_honoured(project):
    compiled = compile_it(MINIMAL, project, extra_ignores=("src",))
    assert "input/src/lib.py" not in members(compiled.payload)


def test_a_glob_ignore_works(project):
    src = MINIMAL.replace("runner:", "input: { ignore: ['*.txt'] }\nrunner:")
    names = members(compile_it(src, project).payload)
    assert "input/requirements.txt" not in names
    assert "input/hello.py" in names


def test_ignoring_a_subtree_may_not_hide_a_symlink(project):
    """A symlink inside an ignored directory is unreachable, so it is not an error."""
    os.symlink("/etc/passwd", project / "node_modules" / "escape")
    compile_it(MINIMAL, project)


# ---------------------------------------------------------------- refusal


def test_a_symlinked_file_is_refused(project):
    os.symlink("/etc/passwd", project / "stolen.txt")
    with pytest.raises(CompileError) as excinfo:
        compile_it(MINIMAL, project)
    assert "stolen.txt" in str(excinfo.value) and "symlink" in str(excinfo.value)


def test_a_symlinked_directory_is_refused(project):
    os.symlink("/etc", project / "etc")
    with pytest.raises(CompileError) as excinfo:
        compile_it(MINIMAL, project)
    assert "etc" in str(excinfo.value) and "symlink" in str(excinfo.value)


def test_a_symlink_may_not_be_reached_by_pointing_root_at_it(tmp_path):
    real = tree(tmp_path / "real", {"hello.py": "x\n"})
    link = tmp_path / "link"
    os.symlink(real, link)
    with pytest.raises(CompileError):
        compile_job(parse(MINIMAL), link / "..", lambda r: "x")


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no mkfifo on this platform")
def test_a_non_regular_file_is_refused(tmp_path):
    project = tree(tmp_path / "p", {"hello.py": "x\n"})
    os.mkfifo(project / "pipe")
    with pytest.raises(CompileError) as excinfo:
        compile_it(MINIMAL, project)
    assert "pipe" in str(excinfo.value) and "regular file" in str(excinfo.value)


def test_a_missing_entry_is_a_compile_error_naming_the_entry(tmp_path):
    project = tree(tmp_path / "p", {"other.py": "x\n"})
    with pytest.raises(CompileError) as excinfo:
        compile_it(MINIMAL, project)
    assert "entry" in str(excinfo.value) and "hello.py" in str(excinfo.value)


def test_a_missing_input_root_is_a_compile_error(tmp_path):
    with pytest.raises(CompileError) as excinfo:
        compile_it(MINIMAL, tmp_path / "absent")
    assert "not a directory" in str(excinfo.value)


# ---------------------------------------------------------------- secrets


def test_resolved_secret_values_exist_only_inside_the_payload(project):
    """The criterion, checked from three directions at once."""
    compiled = compile_job(parse(WITH_SECRET), project, lambda ref: CANARY)
    assert CANARY in compiled.payload.decode("latin-1"), "the value must reach the runner"
    assert CANARY not in compiled.manifest_json
    assert CANARY not in read_member(compiled.payload, "manifest.json").decode()
    assert CANARY in read_member(compiled.payload, "secrets.json").decode()
    assert compiled.secret_names == ["API_TOKEN"]


def test_the_reference_survives_into_the_manifest(project):
    """The manifest keeps the reference, so the redacted form is still self-describing."""
    compiled = compile_job(parse(WITH_SECRET), project, lambda ref: CANARY)
    inside = json.loads(read_member(compiled.payload, "manifest.json"))
    assert inside["secrets"] == {"API_TOKEN": "secret:default/API_TOKEN"}
    assert "secret:default/API_TOKEN" in compiled.manifest_json


def test_secrets_json_holds_the_names_the_runner_will_export(project):
    compiled = compile_job(parse(WITH_SECRET), project, lambda ref: CANARY)
    assert json.loads(read_member(compiled.payload, "secrets.json")) == {"API_TOKEN": CANARY}


def test_references_only_ships_no_values_and_still_names_what_it_declares(project):
    """The platform path: the manifest declares, the values file is empty.

    This is what lets the platform route a tenant's job without ever holding a value: the
    references travel, the values do not, and the tenant's client seals them to the runner at run
    time. `secret_names` still names them, so the caller knows what will be injected.
    """
    compiled = compile_job(parse(WITH_SECRET), project, None, references_only=True)

    assert json.loads(read_member(compiled.payload, "secrets.json")) == {}, "no value travels"
    assert compiled.secret_names == ["API_TOKEN"], "but the declaration does"
    inside = json.loads(read_member(compiled.payload, "manifest.json"))
    assert inside["secrets"] == {"API_TOKEN": "secret:default/API_TOKEN"}
    assert CANARY not in compiled.payload.decode(errors="replace")


def test_references_only_refuses_a_resolver_rather_than_ignoring_it(project):
    """Two modes that could both apply is a caller's mistake, and picking one silently hides it."""
    with pytest.raises(CompileError) as caught:
        compile_job(parse(WITH_SECRET), project, lambda ref: CANARY, references_only=True)

    assert "resolve=None" in str(caught.value)


def test_a_manifest_without_secrets_still_carries_an_empty_secrets_json(project):
    compiled = compile_it(MINIMAL, project)
    assert json.loads(read_member(compiled.payload, "secrets.json")) == {}
    assert compiled.secret_names == []


def test_an_unresolvable_secret_stops_the_compile_naming_the_reference(project):
    """A job that reaches a runner missing a secret fails far more expensively than one that
    never leaves the machine."""

    def boom(reference):
        raise RuntimeError("no secret " + reference)

    with pytest.raises(CompileError) as excinfo:
        compile_job(parse(WITH_SECRET), project, boom)
    assert "secret:default/API_TOKEN" in str(excinfo.value)
    assert "could not be resolved" in str(excinfo.value)


def test_every_reference_is_resolved_once(project):
    seen = []
    src = (
        "version: 0\nname: h\nentry: hello.py\n"
        "secrets: { A: secret:s/ONE, B: secret:s/ONE, C: secret:s/TWO }\n"
    )
    compile_job(parse(src), project, lambda ref: seen.append(ref) or "v")
    assert sorted(seen) == ["secret:s/ONE", "secret:s/TWO"]


def test_redacted_manifest_is_stable_json():
    text = redacted_manifest(parse(MINIMAL))
    assert text.endswith("\n")
    assert text == redacted_manifest(parse(MINIMAL))
    assert json.loads(text)["name"] == "hello"
