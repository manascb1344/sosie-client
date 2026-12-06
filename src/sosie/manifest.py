"""The job manifest, parsed and validated before anything is uploaded.

Two design rules drive this module:

* **A field error names the field and the rule.** "invalid manifest" is useless at 2am; a validator
  that says *which* dotted path is wrong, what was expected, and what was seen is the difference
  between a fix in seconds and a debugging session.
* **An unknown key is rejected, not ignored.** A typo like ``timout_minutes`` that silently falls
  back to a default is how a job runs with settings its author never chose. Every unknown key is an
  error, with a suggestion when one is close.

Validation collects *all* problems rather than stopping at the first, so one round trip reports
everything wrong with the file.
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass
from pathlib import Path

import yaml

from sosie.refs import SecretError, parse_ref

MANIFEST_VERSION = 0

SIMPLE_NAME = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
PYTHON_VERSION = re.compile(r"^3\.\d{1,2}$")
DEPS_FILENAMES = ("uv.lock", "requirements.txt", "pyproject.toml", "environment.yml")
# The labels this project plans onto. A shape-only check would accept ubuntu-9.9, so this is a real
# membership test.
SUPPORTED_LABELS = frozenset(
    {
        "ubuntu-latest",
        "ubuntu-24.04",
        "ubuntu-22.04",
        "ubuntu-24.04-arm",
        "ubuntu-22.04-arm",
        "windows-latest",
        "windows-2022",
        "windows-2025",
        "macos-latest",
        "macos-13",
        "macos-14",
        "macos-15",
    }
)
CAPTURE_KINDS = ("stdout", "stderr", "exit_code")
CHANNELS = ("encrypted-object", "private-repo", "webhook")
RETRY_REASONS = ("runner_lost", "dispatch_stalled")
LANGUAGES = ("python",)


class ManifestError(Exception):
    """One or more field-level problems. Every problem names a dotted path."""

    def __init__(self, problems):
        self.problems = list(problems)
        super().__init__(readable(self.problems))


def readable(problems):
    return "invalid manifest: " + "".join("\n  - " + p for p in problems)


@dataclass(frozen=True)
class Field:
    """One slot in the schema, with the sentence used to explain a violation."""

    kind: str
    default: object = None
    required: bool = False
    sub: dict | None = None
    minimum: int | None = None
    maximum: int | None = None
    choices: tuple | None = None
    rule: str = ""


RUNTIME = {
    "language": Field(
        "str",
        default="python",
        choices=LANGUAGES,
        rule="must be python; phase 0 supports python only",
    ),
    "python": Field("str", default="3.12", rule="must look like 3.12"),
    "deps": Field("str", default=None, rule="must name one of " + ", ".join(DEPS_FILENAMES)),
    "system": Field("list_str", default=[], rule="apt packages, only when no image fits"),
}

RESOURCES = {
    "gpu": Field("int", default=0, minimum=0, rule="hints only; 0 on the free backend"),
    "memory_gb": Field("int", default=4, minimum=1, maximum=16, rule="must be 1..16"),
    "disk_gb": Field("int", default=2, minimum=1, maximum=14, rule="must be 1..14"),
}

RUNNER = {
    "label": Field("str", default="ubuntu-latest", rule="must be a supported GitHub runner label"),
    "container": Field("str", default="", rule="optional image that overrides the label's base"),
    "timeout_minutes": Field(
        "int",
        default=30,
        minimum=1,
        maximum=360,
        rule="must be 1..360; the GitHub job cap is 6 hours",
    ),
    "parallel": Field(
        "int",
        default=1,
        minimum=1,
        maximum=256,
        rule="must be 1..256; GitHub caps a matrix at 256 jobs",
    ),
    "serial": Field("bool", default=True),
    "self_hosted_labels": Field("list_str", default=[]),
    "resources": Field("section", default={}, sub=RESOURCES, rule="see runner.resources"),
}

INPUT = {
    "root": Field("str", default=".", rule="must be a relative directory"),
    "ignore": Field("list_str", default=[".git", "node_modules", "__pycache__"]),
}

OUTPUT = {
    "capture": Field(
        "list_str",
        default=["stdout", "stderr", "exit_code"],
        rule="values must come from " + ", ".join(CAPTURE_KINDS),
    ),
    "files": Field("list_str", default=[], rule="globs, collected alongside the log"),
    "channel": Field("str", default="encrypted-object", choices=CHANNELS),
    "encrypt": Field(
        "str",
        default="user-key",
        choices=("user-key",),
        rule="must be user-key; results are always sealed to the owner",
    ),
    "retention_days": Field("int", default=30, minimum=1, maximum=365),
    "flush_interval_seconds": Field("int", default=60, minimum=0, maximum=3600),
}

CACHE = {"uv": Field("bool", default=True, rule="dependency cache keyed by the lockfile hash")}

RETRY = {
    "attempts": Field("int", default=1, minimum=1, maximum=10),
    "on": Field("list_str", default=[], rule="values must come from " + ", ".join(RETRY_REASONS)),
}

# TOP is declared after the sections because its fields point at their specs.
TOP = {
    "version": Field(
        "int",
        required=True,
        choices=(MANIFEST_VERSION,),
        rule="must be 0; this is manifest v0",
    ),
    "name": Field("str", required=True, rule="must be a short slug matching [a-z0-9][a-z0-9._-]*"),
    "entry": Field(
        "str", required=True, rule="must be a relative path to a file inside input.root"
    ),
    "args": Field("list_str", default=[]),
    "runtime": Field("section", default={}, sub=RUNTIME),
    "runner": Field("section", default={}, sub=RUNNER),
    "env": Field("map_str", default={}),
    "secrets": Field("map_str", default={}, rule="values must be secret:scope/NAME references"),
    "input": Field("section", default={}, sub=INPUT),
    "output": Field("section", default={}, sub=OUTPUT),
    "cache": Field("section", default={}, sub=CACHE),
    "retry": Field("section", default={}, sub=RETRY),
}

SECTIONS = {
    "runtime": RUNTIME,
    "runner": RUNNER,
    "input": INPUT,
    "output": OUTPUT,
    "cache": CACHE,
    "retry": RETRY,
}

# The kinds _walk type-checks itself; "section" is handled by the walk, not by _type_ok.
TYPE_KINDS = frozenset({"str", "int", "bool", "list_str", "map_str"})
DECLARED_KINDS = TYPE_KINDS | {"section"}


def check_schema(schema: dict, prefix: str = "schema.") -> list:
    """Problems with the SCHEMA itself: an unknown kind, a section with nothing under it, or a
    sub-schema on something that is not a section. Recurses, because a nested section is exactly
    where the walk's assumptions could break next.

    The walk trusts this. It reads fd.sub for a section without asking whether there is one, and it
    hands sections to the recursion rather than to _type_ok - which is only sound while every
    section, at every depth, declares a sub-schema and no other kind declares one. The schema is
    this module's own data, so the check runs at import: a malformed schema is a broken build, not a
    bad manifest.

    The check is what makes the walk's simplicity safe: without it, a malformed schema would fail
    later as an attribute error somewhere inside the walk instead of at the point that names it.
    """
    problems = []
    for key, fd in schema.items():
        where = prefix + key
        if fd.kind not in DECLARED_KINDS:
            problems.append(where + ": unknown kind " + repr(fd.kind))
            continue
        if fd.kind == "section":
            if not fd.sub:
                problems.append(where + ": a section needs a sub-schema")
            else:
                problems.extend(check_schema(fd.sub, where + "."))
        elif fd.sub is not None:
            problems.append(where + ": a sub-schema belongs to a section")
    return problems


def _check_schema_at_import() -> None:
    """TOP is the schema of Fields; SECTIONS is only a name for its sub-schemas."""
    problems = check_schema(TOP)
    if problems:
        raise AssertionError("this module's schema is malformed: " + "; ".join(problems))


_check_schema_at_import()


@dataclass
class Manifest:
    """A validated manifest, with defaults filled in."""

    version: int
    name: str
    entry: str
    args: list
    runtime: dict
    runner: dict
    env: dict
    secrets: dict
    input: dict
    output: dict
    cache: dict
    retry: dict
    source: str | None = None

    def secret_refs(self) -> list:
        """Every `secret:scope/NAME` the manifest asks for, sorted and deduplicated."""
        return sorted(set(self.secrets.values()))

    def to_dict(self) -> dict:
        return {
            k: getattr(self, k)
            for k in (
                "version",
                "name",
                "entry",
                "args",
                "runtime",
                "runner",
                "env",
                "secrets",
                "input",
                "output",
                "cache",
                "retry",
            )
        }


def _type_ok(value, kind):
    if kind == "int":
        return isinstance(value, int) and not isinstance(value, bool)
    if kind == "str":
        return isinstance(value, str)
    if kind == "bool":
        return isinstance(value, bool)
    if kind == "list_str":
        return isinstance(value, list) and all(isinstance(v, str) for v in value)
    if kind == "map_str":
        return isinstance(value, dict) and all(
            isinstance(k, str) and isinstance(v, str) for k, v in value.items()
        )
    return False


def _expected(kind):
    return {
        "int": "an integer",
        "str": "a string",
        "bool": "true or false",
        "list_str": "a list of strings",
        "map_str": "a mapping of strings to strings",
        "section": "a mapping",
    }[kind]


def _suggest(key, allowed):
    close = difflib.get_close_matches(key, list(allowed), n=1, cutoff=0.6)
    return (" (did you mean " + close[0] + "?)") if close else ""


def _walk(data, spec, prefix, problems):
    """Fill defaults, reject unknown keys, and type-check every declared field."""
    for key in sorted(set(data) - set(spec), key=str):
        problems.append(
            prefix
            + str(key)
            + ": unknown key"
            + _suggest(str(key), spec)
            + "; allowed here: "
            + (", ".join(sorted(spec)) or "(none)")
        )
    out = {}
    for key, fd in spec.items():
        path = prefix + key
        if key not in data:
            if fd.required:
                problems.append(path + ": required; " + fd.rule)
                continue
            if fd.kind == "section":
                out[key] = _walk({}, fd.sub, path + ".", problems)
                continue
            out[key] = fd.default
            continue
        value = data[key]
        if value is None and not fd.required and fd.default is None:
            # The schema declares this field nullable - its own default is None - so an explicit
            # null means "not set". A materialised manifest is what the client posts and what the
            # bundle carries, and it has every key present, so without this the server would
            # refuse the manifest the client just accepted.
            out[key] = fd.default
            continue
        if fd.kind == "section":
            if not isinstance(value, dict):
                problems.append(path + ": must be a mapping, got " + type(value).__name__)
                continue
            out[key] = _walk(value, fd.sub, path + ".", problems)
            continue
        if not _type_ok(value, fd.kind):
            problems.append(path + ": must be " + _expected(fd.kind) + ", got " + _describe(value))
            continue
        if fd.choices is not None and value not in fd.choices:
            problems.append(
                path
                + ": must be one of "
                + ", ".join(repr(c) for c in fd.choices)
                + ", got "
                + repr(value)
                + ("; " + fd.rule if fd.rule else "")
            )
            continue
        if fd.minimum is not None and isinstance(value, int) and value < fd.minimum:
            problems.append(
                path
                + ": "
                + repr(value)
                + " is below the minimum "
                + str(fd.minimum)
                + ("; " + fd.rule if fd.rule else "")
            )
            continue
        if fd.maximum is not None and isinstance(value, int) and value > fd.maximum:
            problems.append(
                path
                + ": "
                + repr(value)
                + " is above the maximum "
                + str(fd.maximum)
                + ("; " + fd.rule if fd.rule else "")
            )
            continue
        out[key] = value
    return out


def _describe(value):
    if isinstance(value, str):
        return "the string " + repr(value)
    return repr(value)


def _check_manifest_shape(m, already):
    """Checks that need the whole document, so they run after the walk.

    `already` holds the paths the walk has reported, because a field that is missing or the wrong
    type must not then be reported a second time as "not a slug" or "not a supported label".
    """
    problems = []

    def add(path, message):
        if path not in already:
            problems.append(path + ": " + message)

    if not SIMPLE_NAME.match(m.name):
        add("name", repr(m.name) + " must be a short slug matching [a-z0-9][a-z0-9._-]*")
    if m.entry.startswith("/") or ".." in Path(m.entry).parts:
        add(
            "entry",
            repr(m.entry) + " must be a relative path inside input.root, without ..",
        )
    for key, value in m.secrets.items():
        try:
            parse_ref(value)
        except SecretError:
            add(
                "secrets." + key,
                repr(value) + " must be a secret:scope/NAME reference, not a "
                "literal value; a value here would travel in the manifest",
            )
    deps = m.runtime.get("deps")
    if deps and Path(deps).name not in DEPS_FILENAMES:
        add(
            "runtime.deps",
            repr(deps) + " must name one of " + ", ".join(DEPS_FILENAMES),
        )
    python = m.runtime.get("python")
    if python is not None and not PYTHON_VERSION.match(str(python)):
        add("runtime.python", repr(python) + " must look like 3.12")
    label = str(m.runner.get("label", ""))
    if label not in SUPPORTED_LABELS:
        close = difflib.get_close_matches(label, sorted(SUPPORTED_LABELS), n=1, cutoff=0.6)
        hint = (" (did you mean " + close[0] + "?)") if close else ""
        add(
            "runner.label",
            repr(label)
            + " is not a runner label this project plans onto"
            + hint
            + "; supported: "
            + ", ".join(sorted(SUPPORTED_LABELS)),
        )
    for item in m.output.get("capture", []):
        if item not in CAPTURE_KINDS:
            add(
                "output.capture",
                repr(item) + " must come from " + ", ".join(CAPTURE_KINDS),
            )
    for item in m.retry.get("on", []):
        if item not in RETRY_REASONS:
            add("retry.on", repr(item) + " must come from " + ", ".join(RETRY_REASONS))
    root = m.input.get("root", ".")
    if root != "." and Path(root).is_absolute():
        add("input.root", repr(root) + " must be a relative directory")
    return problems


class ManifestLoader(yaml.SafeLoader):
    """A YAML loader that keeps `on`, `off`, `yes` and `no` as strings.

    YAML 1.1 - which PyYAML implements - resolves those to booleans, so the documented field
    ``retry.on`` would arrive as the key ``True`` and the retry configuration would be silently
    lost. The manifest schema is written in terms of string keys, and YAML 1.2's core schema agrees,
    so only ``true`` and ``false`` are booleans here.
    """


ManifestLoader.yaml_implicit_resolvers = {
    first: [(tag, regexp) for tag, regexp in entries if tag != "tag:yaml.org,2002:bool"]
    for first, entries in yaml.SafeLoader.yaml_implicit_resolvers.items()
}
ManifestLoader.add_implicit_resolver(
    "tag:yaml.org,2002:bool",
    re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$"),
    list("tTfF"),
)


def parse(text, source=None):
    """Parse and validate manifest YAML. Raises ManifestError listing every problem."""
    try:
        data = yaml.load(text, Loader=ManifestLoader)
    except yaml.YAMLError as exc:
        raise ManifestError(["<file>: not valid YAML: " + str(exc).replace("\n", " ")]) from exc
    if data is None:
        raise ManifestError(["<file>: the manifest is empty"])
    if not isinstance(data, dict):
        raise ManifestError(["<file>: the manifest must be a mapping, got " + type(data).__name__])
    problems = []
    filled = _walk(data, TOP, "", problems)
    # Built even when the walk reported problems, so the shape checks can contribute their own.
    # A field the walk already rejected is skipped there, so nothing is reported twice.
    m = Manifest(
        version=filled.get("version", MANIFEST_VERSION),
        name=filled.get("name", ""),
        entry=filled.get("entry", ""),
        args=filled.get("args", []),
        runtime=filled.get("runtime", {}),
        runner=filled.get("runner", {}),
        env=filled.get("env", {}),
        secrets=filled.get("secrets", {}),
        input=filled.get("input", {}),
        output=filled.get("output", {}),
        cache=filled.get("cache", {}),
        retry=filled.get("retry", {}),
        source=source,
    )
    problems.extend(_check_manifest_shape(m, {p.split(":", 1)[0] for p in problems}))
    if problems:
        raise ManifestError(problems)
    return m


def load(path):
    """Read and validate a manifest file."""
    path = Path(path)
    if not path.exists():
        raise ManifestError([str(path) + ": no such manifest"])
    return parse(path.read_text(encoding="utf-8"), source=str(path))
