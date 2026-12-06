"""The manifest schema and validator.

The two criteria that carry the design are that a bad field error *names the field and the
rule*, and that an unknown key is *rejected rather than ignored* - a silently ignored typo is how a
job runs with settings its author never chose.
"""

import pytest

from sosie.manifest import (
    MANIFEST_VERSION,
    SUPPORTED_LABELS,
    Manifest,
    ManifestError,
    load,
    parse,
)

# The minimal example: if the documented example does not parse, the validator is wrong.
HELLO = """
version: 0
name: hello
entry: hello.py
runtime: { language: python, python: "3.12", deps: requirements.txt }
runner: { label: ubuntu-24.04, timeout_minutes: 5 }
output: { capture: [stdout, stderr, exit_code] }
"""

FULL = """
version: 0
name: nightly-report
entry: main.py
args: ["--date", "2026-10-18"]
runtime:
  language: python
  python: "3.12"
  deps: uv.lock
  system: []
runner:
  label: ubuntu-24.04
  timeout_minutes: 30
  parallel: 2
  serial: true
  resources: { gpu: 0, memory_gb: 8, disk_gb: 4 }
env:
  LOG_LEVEL: info
secrets:
  API_TOKEN: secret:github/API_TOKEN
input:
  root: .
  ignore: [".git", "node_modules"]
output:
  capture: [stdout, stderr, exit_code]
  files: ["out/**"]
  retention_days: 7
cache: { uv: true }
retry: { attempts: 2, on: [runner_lost] }
"""


def test_the_docs_example_parses():
    m = parse(HELLO)
    assert isinstance(m, Manifest)
    assert m.version == MANIFEST_VERSION == 0
    assert m.name == "hello" and m.entry == "hello.py"


def test_the_full_example_parses_and_keeps_its_values():
    m = parse(FULL)
    assert m.args == ["--date", "2026-10-18"]
    assert m.runner["timeout_minutes"] == 30 and m.runner["parallel"] == 2
    assert m.runner["resources"]["memory_gb"] == 8
    assert m.output["files"] == ["out/**"] and m.output["retention_days"] == 7
    assert m.retry == {"attempts": 2, "on": ["runner_lost"]}


def test_every_section_is_filled_with_its_defaults():
    """A missing section must still be usable: downstream tasks read these dictionaries directly."""
    m = parse(HELLO)
    assert m.output["channel"] == "encrypted-object"
    assert m.output["encrypt"] == "user-key"
    assert m.output["flush_interval_seconds"] == 60
    assert m.input["root"] == "." and ".git" in m.input["ignore"]
    assert m.runner["resources"] == {"gpu": 0, "memory_gb": 4, "disk_gb": 2}
    assert m.runner["serial"] is True and m.runner["self_hosted_labels"] == []
    assert m.cache["uv"] is True
    assert m.retry["attempts"] == 1 and m.retry["on"] == []
    assert m.runtime["system"] == [] and m.secrets == {} and m.env == {}


def test_optional_defaults_are_not_invented_for_missing_optional_keys():
    """runtime.deps is optional and has no sensible default, so it stays absent, not guessed."""
    assert parse("version: 0\nname: h\nentry: h.py\n").runtime["deps"] is None
    assert parse(HELLO).runtime["deps"] == "requirements.txt"


def test_a_nullable_field_may_arrive_as_an_explicit_null():
    """The client posts the defaults-filled mapping, so a nullable field arrives as an explicit
    null.

    `submit --server` sends `manifest_json`, where every key the schema knows is present. Refusing
    that made the tenant path reject any manifest omitting `runtime.deps` - including the
    repository's own `examples/hello.yaml` - with the server refusing the manifest the client had
    just accepted.
    """
    nulls = "version: 0\nname: h\nentry: h.py\nruntime: { deps: null }\n"
    assert parse(nulls).runtime["deps"] is None


def test_a_field_with_a_real_default_may_not_arrive_as_null():
    """The nullable rule must not excuse a null where the schema has a value of its own."""
    nulls = "version: 0\nname: h\nentry: h.py\nruntime: { python: null }\n"
    with pytest.raises(ManifestError) as caught:
        parse(nulls)

    assert "runtime.python" in str(caught.value)
    assert "must be a string" in str(caught.value)


@pytest.mark.parametrize(
    "field, fragment, source",
    [
        ("version", "must be one of 0", "version: 1\nname: hello\nentry: hello.py\n"),
        ("entry", "required", "version: 0\nname: hello\n"),
        ("name", "required", "version: 0\nentry: hello.py\n"),
        (
            "runner.timeout_minutes",
            "above the maximum 360",
            "version: 0\nname: h\nentry: h.py\nrunner: { timeout_minutes: 600 }\n",
        ),
        (
            "runner.timeout_minutes",
            "below the minimum 1",
            "version: 0\nname: h\nentry: h.py\nrunner: { timeout_minutes: 0 }\n",
        ),
        (
            "runner.parallel",
            "above the maximum 256",
            "version: 0\nname: h\nentry: h.py\nrunner: { parallel: 257 }\n",
        ),
        (
            "runner.label",
            "not a runner label this project plans onto",
            "version: 0\nname: h\nentry: h.py\nrunner: { label: ubuntu-9.9 }\n",
        ),
        (
            "runner.resources.memory_gb",
            "above the maximum 16",
            "version: 0\nname: h\nentry: h.py\nrunner: { resources: { memory_gb: 99 } }\n",
        ),
        (
            "runtime.python",
            "must look like 3.12",
            "version: 0\nname: h\nentry: h.py\nruntime: { python: three }\n",
        ),
        (
            "runtime.deps",
            "must name one of",
            "version: 0\nname: h\nentry: h.py\nruntime: { deps: Pipfile }\n",
        ),
        (
            "runtime.language",
            "must be one of",
            "version: 0\nname: h\nentry: h.py\nruntime: { language: rust }\n",
        ),
        (
            "output.capture",
            "must come from stdout, stderr, exit_code",
            "version: 0\nname: h\nentry: h.py\noutput: { capture: [telepathy] }\n",
        ),
        (
            "output.channel",
            "must be one of",
            "version: 0\nname: h\nentry: h.py\noutput: { channel: carrier-pigeon }\n",
        ),
        (
            "output.encrypt",
            "must be one of",
            "version: 0\nname: h\nentry: h.py\noutput: { encrypt: none }\n",
        ),
        (
            "retry.on",
            "must come from runner_lost, dispatch_stalled",
            "version: 0\nname: h\nentry: h.py\nretry: { on: [vibes] }\n",
        ),
        (
            "retry.attempts",
            "above the maximum 10",
            "version: 0\nname: h\nentry: h.py\nretry: { attempts: 99 }\n",
        ),
    ],
)
def test_each_invalid_field_names_the_field_and_the_rule(field, fragment, source):
    """The criterion: an error naming the field AND the rule, not a bare 'invalid manifest'."""
    with pytest.raises(ManifestError) as excinfo:
        parse(source)
    problems = excinfo.value.problems
    matching = [p for p in problems if p.startswith(field + ":")]
    assert matching, "no problem names the field " + field + "; got " + str(problems)
    assert any(fragment in p for p in matching), (
        "the problem for "
        + field
        + " does not state the rule "
        + repr(fragment)
        + "; got "
        + str(matching)
    )
    assert "invalid manifest" in str(excinfo.value)


def test_a_wrong_type_names_the_field_and_what_was_seen():
    with pytest.raises(ManifestError) as excinfo:
        parse("version: 0\nname: h\nentry: h.py\nrunner: { timeout_minutes: lots }\n")
    message = str(excinfo.value)
    assert "runner.timeout_minutes" in message
    assert "must be an integer" in message and "lots" in message


def test_an_unknown_key_is_rejected_with_a_suggestion():
    """The criterion: rejected, not ignored. The suggestion is what makes it fixable at a glance."""
    with pytest.raises(ManifestError) as excinfo:
        parse("version: 0\nname: h\nentry: h.py\nrunner: { timout_minutes: 5 }\n")
    message = str(excinfo.value)
    assert "runner.timout_minutes" in message
    assert "unknown key" in message
    assert "timeout_minutes" in message, "a near-miss should be suggested: " + message


def test_an_unknown_top_level_key_is_rejected():
    with pytest.raises(ManifestError) as excinfo:
        parse("version: 0\nname: h\nentry: h.py\nruner: {}\n")
    assert "runer: unknown key" in str(excinfo.value)
    assert "runner" in str(excinfo.value)


def test_an_unknown_key_in_a_nested_section_is_rejected():
    with pytest.raises(ManifestError) as excinfo:
        parse("version: 0\nname: h\nentry: h.py\nrunner: { resources: { gpus: 1 } }\n")
    assert "runner.resources.gpus: unknown key" in str(excinfo.value)


def test_an_unknown_key_never_appears_in_the_parsed_result():
    """Rejected means rejected: the key must not survive into the document downstream tasks read."""
    m = parse(HELLO)
    assert "timout_minutes" not in m.runner
    assert set(m.to_dict()) == set(
        [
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
        ]
    )


def test_all_problems_are_reported_in_one_pass():
    """One round trip should report everything wrong, not just the first field."""
    source = (
        "version: 1\nname: Hello World\nentry: ../escape.py\n"
        "runner: { timeout_minutes: 600, label: nope }\n"
    )
    with pytest.raises(ManifestError) as excinfo:
        parse(source)
    problems = excinfo.value.problems
    assert len(problems) >= 5, problems
    for field in ("version", "name", "entry", "runner.timeout_minutes", "runner.label"):
        assert any(p.startswith(field + ":") for p in problems), field + " not in " + str(problems)


def test_a_literal_secret_is_refused():
    """A value in `secrets` would travel inside the manifest. Only references are allowed."""
    with pytest.raises(ManifestError) as excinfo:
        parse("version: 0\nname: h\nentry: h.py\nsecrets: { API_TOKEN: hunter2 }\n")
    message = str(excinfo.value)
    assert "secrets.API_TOKEN" in message and "secret:scope/NAME" in message
    assert "hunter2" in message


def test_secret_references_are_collected_once_each():
    source = (
        "version: 0\nname: h\nentry: h.py\n"
        "secrets: { A: secret:s/ONE, B: secret:s/ONE, C: secret:s/TWO }\n"
    )
    assert parse(source).secret_refs() == ["secret:s/ONE", "secret:s/TWO"]


def test_entry_may_not_escape_the_input_root():
    for entry in ("/etc/passwd", "../outside.py", "a/../../b.py"):
        with pytest.raises(ManifestError) as excinfo:
            parse("version: 0\nname: h\nentry: " + entry + "\n")
        assert any(p.startswith("entry:") for p in excinfo.value.problems), entry


def test_name_must_be_a_slug():
    with pytest.raises(ManifestError) as excinfo:
        parse("version: 0\nname: Hello World\nentry: h.py\n")
    assert "name:" in str(excinfo.value)


def test_a_non_mapping_document_is_refused():
    for source in ("- a\n- b\n", "just a string\n"):
        with pytest.raises(ManifestError) as excinfo:
            parse(source)
        assert "must be a mapping" in str(excinfo.value)


def test_an_empty_manifest_is_refused():
    for source in ("", "   \n", "# only a comment\n"):
        with pytest.raises(ManifestError) as excinfo:
            parse(source)
        assert "empty" in str(excinfo.value)


def test_invalid_yaml_is_refused_with_a_readable_message():
    """PyYAML's own multi-line error is collapsed to one line, so a report stays scannable."""
    with pytest.raises(ManifestError) as excinfo:
        parse("version: 0\nname: [unclosed\n")
    problems = excinfo.value.problems
    assert len(problems) == 1, problems
    assert "not valid YAML" in problems[0]
    assert "\n" not in problems[0], "the YAML error should be collapsed onto one line"


def test_load_reads_a_file_and_records_its_source(tmp_path):
    path = tmp_path / "hello.yaml"
    path.write_text(HELLO, encoding="utf-8")
    m = load(path)
    assert m.name == "hello" and m.source == str(path)


def test_load_of_a_missing_file_names_the_path(tmp_path):
    with pytest.raises(ManifestError) as excinfo:
        load(tmp_path / "absent.yaml")
    assert "absent.yaml" in str(excinfo.value)


def test_the_supported_labels_are_the_ones_this_project_plans_onto():
    for label in ("ubuntu-latest", "ubuntu-24.04", "windows-2022", "macos-14"):
        assert label in SUPPORTED_LABELS
        parse("version: 0\nname: h\nentry: h.py\nrunner: { label: " + label + " }\n")


def test_to_dict_is_round_trippable():
    m = parse(FULL)
    assert parse(__import__("yaml").safe_dump(m.to_dict())).runner == m.runner


def test_the_schema_this_module_ships_is_well_formed():
    """The walk trusts the schema: it reads a section's sub-schema without asking whether there is
    one, and it never hands a section to the type check. This asserts the property those removals
    rest on, so a future Field cannot quietly break either assumption."""
    from sosie.manifest import TOP, check_schema

    assert check_schema(TOP) == []


def test_a_section_without_a_sub_schema_is_a_broken_schema():
    from sosie.manifest import Field, check_schema

    assert check_schema({"x": Field("section", sub=None)}) == [
        "schema.x: a section needs a sub-schema"
    ]


def test_an_unknown_kind_is_a_broken_schema():
    from sosie.manifest import Field, check_schema

    assert check_schema({"x": Field("nonsense")}) == ["schema.x: unknown kind 'nonsense'"]


def test_a_sub_schema_on_a_scalar_is_a_broken_schema():
    from sosie.manifest import Field, check_schema

    broken = {"x": Field("str", sub={"y": Field("str")})}
    assert check_schema(broken) == ["schema.x: a sub-schema belongs to a section"]


def test_a_section_that_is_not_a_mapping_names_the_field_and_the_type():
    """The boundary a section field has that a scalar does not: `runner: 5` is a shape error, and it
    says which field and what it got rather than failing later with an attribute error."""
    with pytest.raises(ManifestError) as caught:
        parse(HELLO.replace("runner: { label: ubuntu-24.04, timeout_minutes: 5 }", "runner: 5"))
    assert "runner: must be a mapping, got int" in str(caught.value)


def test_a_type_error_shows_the_offending_value_readably():
    with pytest.raises(ManifestError) as caught:
        parse(HELLO.replace("name: hello", "name: 5"))
    assert "name: must be a string" in str(caught.value), str(caught.value)
    assert "got 5" in str(caught.value), str(caught.value)


def test_an_absolute_input_root_is_refused():
    """`input.root` is what gets bundled and uploaded, so an absolute path would be a request to
    package something outside the project - refused by name."""
    source = HELLO + "input: { root: /etc }\n"
    with pytest.raises(ManifestError) as caught:
        parse(source)
    assert "input.root" in str(caught.value) and "relative" in str(caught.value)


def test_the_type_gate_rejects_a_kind_it_does_not_know():
    """The type check's fallthrough: an unknown kind is not silently accepted as anything."""
    from sosie.manifest import _type_ok

    assert _type_ok("anything", "nonsense") is False


def test_the_import_guard_raises_when_the_schema_is_broken(monkeypatch):
    """`_check_schema_at_import` is what makes a malformed schema a broken build. Its logic is
    `check_schema`, tested above; this proves the guard actually raises rather than returning a list
    nobody reads."""
    from sosie import manifest

    monkeypatch.setattr(manifest, "TOP", {"x": manifest.Field("nonsense")})
    with pytest.raises(AssertionError) as caught:
        manifest._check_schema_at_import()
    assert "schema is malformed" in str(caught.value)
    assert "unknown kind" in str(caught.value)


def test_the_schema_check_reaches_into_a_nested_sub_schema():
    """The walk recurses into sections, so the check must too: a future nested section with no
    sub-schema would otherwise break the walk with an attribute error instead of failing the build
    here, with the path that names it."""
    from sosie.manifest import Field, check_schema

    nested = {"outer": Field("section", sub={"inner": Field("section", sub=None)})}
    assert check_schema(nested) == ["schema.outer.inner: a section needs a sub-schema"]

    deep = {"outer": Field("section", sub={"inner": Field("section", sub={"x": Field("nope")})})}
    assert check_schema(deep) == ["schema.outer.inner.x: unknown kind 'nope'"]
