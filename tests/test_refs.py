"""Secret references - the ``secret:scope/NAME`` shape, parsed and formatted.

`sosie.refs` is a leaf of its own: the syntax is all the client needs, and nothing else.
"""

import pytest

from sosie.refs import SecretError, format_ref, parse_ref


def test_parse_ref_accepts_and_normalises():
    assert parse_ref("secret:default/TOKEN") == ("default", "TOKEN")
    assert parse_ref("secret:TOKEN") == ("default", "TOKEN")
    assert format_ref("prod", "TOKEN") == "secret:prod/TOKEN"


@pytest.mark.parametrize(
    "bad", ["TOKEN", "secret:", "secret:/TOKEN", "secret:scope/", "secret:a/b/c"]
)
def test_parse_ref_rejects_malformed_references(bad):
    with pytest.raises(SecretError):
        parse_ref(bad)
