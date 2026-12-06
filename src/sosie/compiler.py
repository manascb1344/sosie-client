"""
Compile a validated manifest plus its input tree into the bundle payload.

The payload is a tar of ``manifest.json`` + the input tree + the resolved secrets. Three
properties are load-bearing:

* **The bytes are deterministic.** Same manifest and same tree give a byte-identical tar and
therefore the same sha256. Without that, the hash identifies nothing, an unchanged job looks
changed, and a test has no stable thing to compare against. Every source of variation is pinned
here: entry order, mtime, uid/gid, uname/gname, mode, and JSON key order.
* **Resolved secret values exist only inside the payload.** The bundle is what gets encrypted, so
this is the one place a value may appear. The manifest inside the tar keeps its
``secret:scope/NAME`` references, and the stored copy is the redacted one - so a log line, a
database row or a printed summary never carries a value.
* **Ignored paths are absent and symlinks are refused.** An ignore rule that only hides a path
from a listing is not an ignore rule. A symlink is refused rather than followed: following one
would pull a file from outside the declared input root into a bundle that is about to leave the
machine.
"""

from __future__ import annotations

import fnmatch
import hashlib
import io
import json
import os
import tarfile
from dataclasses import dataclass, field
from pathlib import Path

from sosie.manifest import Manifest

MANIFEST_NAME = "manifest.json"
SECRETS_NAME = "secrets.json"
INPUT_DIR = "input"

# Pinned so the tar is byte-identical across machines and runs.
FIXED_MTIME = 0
FIXED_UID = 0
FIXED_GID = 0
FILE_MODE = 0o644
DIR_MODE = 0o755


class CompileError(Exception):
    """The job could not be compiled, with the reason naming the path or the reference."""


@dataclass
class CompiledBundle:
    """The payload and everything downstream needs to know about it without opening it."""

    payload: bytes
    sha256: str
    manifest_json: str
    file_count: int
    input_names: list = field(default_factory=list)
    secret_names: list = field(default_factory=list)
    ignored: list = field(default_factory=list)

    @property
    def size(self) -> int:
        return len(self.payload)


def redacted_manifest(manifest: Manifest) -> str:
    """The manifest as JSON with secret *references* intact and values never present.

    This is the form stored in the job row and shown by any command that prints a manifest.
    """
    return json.dumps(manifest.to_dict(), sort_keys=True, indent=2) + "\n"


def _secrets_json(values: dict) -> str:
    return json.dumps(values, sort_keys=True, indent=2) + "\n"


def _is_ignored(relative: str, patterns) -> bool:
    """True when the path, or any of its parents, matches a pattern.

    Matching a parent matters: once a directory is ignored its whole subtree is, and the walk never
    descends into it - which is what makes an ignored path genuinely *absent* rather than merely
    unlisted.
    """
    parts = relative.split("/")
    for i in range(1, len(parts) + 1):
        candidate = "/".join(parts[:i])
        for pattern in patterns:
            if fnmatch.fnmatch(candidate, pattern) or fnmatch.fnmatch(parts[i - 1], pattern):
                return True
    return False


def collect_inputs(root: Path, patterns) -> tuple:
    """Return (files, ignored) for the input tree, refusing anything that is not a regular file."""
    root = Path(root)
    if not root.is_dir():
        raise CompileError("input.root: " + str(root) + " is not a directory")
    files, ignored = [], []
    for current, dirnames, filenames in os.walk(root, followlinks=False):
        here = Path(current)
        relative_dir = here.relative_to(root).as_posix()
        prefix = "" if relative_dir == "." else relative_dir + "/"
        keep = []
        for name in sorted(dirnames):
            relative = prefix + name
            target = here / name
            if _is_ignored(relative, patterns):
                ignored.append(relative)
                continue
            if target.is_symlink():
                raise CompileError(
                    "input: " + relative + " is a symlink; symlinks are refused "
                    "because following one would bundle a file from outside " + str(root)
                )
            keep.append(name)
        dirnames[:] = keep
        for name in sorted(filenames):
            relative = prefix + name
            target = here / name
            if _is_ignored(relative, patterns):
                ignored.append(relative)
                continue
            if target.is_symlink():
                raise CompileError(
                    "input: " + relative + " is a symlink; symlinks are refused "
                    "because following one would bundle a file from outside " + str(root)
                )
            if not target.is_file():
                raise CompileError("input: " + relative + " is not a regular file")
            files.append((relative, target))
    return files, ignored


def _add_bytes(tar: tarfile.TarFile, name: str, data: bytes, mode: int = FILE_MODE) -> None:
    info = tarfile.TarInfo(name)
    info.size = len(data)
    info.mtime = FIXED_MTIME
    info.mode = mode
    info.uid = FIXED_UID
    info.gid = FIXED_GID
    info.uname = ""
    info.gname = ""
    tar.addfile(info, io.BytesIO(data))


def build_tar(manifest_json: str, secrets_json: str, inputs) -> bytes:
    """The payload: manifest.json, secrets.json, then input/**, all with pinned metadata.

    Entries are added in sorted order and every varying field is fixed, so the same inputs produce
    the same bytes on any machine. Only regular files get entries; empty directories do not survive,
    which is the one thing a caller could be surprised by.
    """
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w", format=tarfile.GNU_FORMAT) as tar:
        _add_bytes(tar, MANIFEST_NAME, manifest_json.encode())
        _add_bytes(tar, SECRETS_NAME, secrets_json.encode())
        for relative, source in sorted(inputs, key=lambda pair: pair[0]):
            _add_bytes(tar, INPUT_DIR + "/" + relative, source.read_bytes())
    return buffer.getvalue()


def compile_job(
    manifest: Manifest, root, resolve, extra_ignores=(), references_only: bool = False
) -> CompiledBundle:
    """Compile a manifest and its input tree.

    `resolve` maps a ``secret:scope/NAME`` reference to its plaintext and is called for every
    reference the manifest declares; a reference it cannot resolve fails the compilation, because a
    job that reaches a runner missing a secret fails far more expensively than one that never left.

    `references_only` is the platform path: the manifest still declares its references and
    `secret_refs` still names them, but the values file ships **empty** and the tenant's own client
    seals the values to the runner at run time. The platform therefore never holds a value.
    `resolve` is not called at all in this mode - passing one is a caller's mistake rather than a
    silent fallback.
    """
    if references_only and resolve is not None:
        raise CompileError(
            "references_only compiles ship no values, so no resolver applies; pass resolve=None"
        )
    root = Path(root)
    patterns = tuple(manifest.input.get("ignore", [])) + tuple(extra_ignores)
    inputs, ignored = collect_inputs(root, patterns)

    names = [relative for relative, _ in inputs]
    if manifest.entry not in names:
        raise CompileError(
            "entry: "
            + repr(manifest.entry)
            + " is not among the input files ("
            + str(len(names))
            + " collected from "
            + str(root)
            + "); a job whose "
            "entrypoint is missing would fail on the runner instead of here"
        )

    resolved = {}
    if not references_only:
        for reference in manifest.secret_refs():
            try:
                resolved[_secret_name(reference)] = resolve(reference)
            except Exception as exc:
                raise CompileError(
                    "secrets: " + reference + " could not be resolved: " + str(exc)
                ) from exc

    declared = sorted(_secret_name(reference) for reference in manifest.secret_refs())
    manifest_json = redacted_manifest(manifest)
    secrets_json = _secrets_json(resolved)
    payload = build_tar(manifest_json, secrets_json, inputs)
    return CompiledBundle(
        payload=payload,
        sha256=hashlib.sha256(payload).hexdigest(),
        manifest_json=manifest_json,
        file_count=len(names),
        input_names=names,
        secret_names=declared if references_only else sorted(resolved),
        ignored=sorted(ignored),
    )


def _secret_name(reference: str) -> str:
    """`secret:scope/NAME` -> the environment name the runner will use, which is NAME."""
    return reference.rsplit("/", 1)[-1]


def extract_to(payload: bytes, destination) -> Path:
    """Unpack a bundle payload. Used by tests."""
    destination = Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(payload), mode="r") as tar:
        for member in tar.getmembers():
            if not member.isfile():
                continue
            target = destination / member.name
            target.parent.mkdir(parents=True, exist_ok=True)
            handle = tar.extractfile(member)
            target.write_bytes(handle.read() if handle else b"")
    return destination
