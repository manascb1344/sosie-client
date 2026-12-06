"""Secret references: the ``secret:scope/NAME`` shape, parsed and formatted.

A reference is a name, never a value, so it can travel through a manifest, a log or a bundle
comment harmlessly. This module is a leaf on purpose: it needs the reference syntax and nothing
else.

The error lives beside the parser because every caller of the parser handles it.
"""

from __future__ import annotations

REF_PREFIX = "secret:"
DEFAULT_SCOPE = "default"


class SecretError(Exception):
    """A secret was not set, not found, or not addressable."""


def parse_ref(ref: str) -> tuple[str, str]:
    """``secret:scope/NAME`` -> ``(scope, NAME)``; ``secret:NAME`` uses the default scope."""
    if not ref.startswith(REF_PREFIX):
        raise SecretError("a secret reference looks like secret:scope/NAME, not " + repr(ref))
    body = ref[len(REF_PREFIX) :]
    if not body:
        raise SecretError("a secret reference needs a name after " + repr(REF_PREFIX))
    scope, sep, name = body.partition("/")
    if not sep:
        scope, name = DEFAULT_SCOPE, body
    if not scope or not name:
        raise SecretError("a secret reference needs a scope and a name: " + repr(ref))
    if "/" in name:
        raise SecretError("a secret name cannot contain a slash: " + repr(ref))
    return scope, name


def format_ref(scope: str, name: str) -> str:
    return REF_PREFIX + scope + "/" + name
