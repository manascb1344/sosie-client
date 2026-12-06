"""Where sosie keeps its state.

One home directory, overridable with ``SOSIE_HOME`` so that tests and a second machine can point
somewhere else without touching the code. The directory is 0700: it holds the tenant token, and
that is nobody else's business.
"""

from __future__ import annotations

import os
from pathlib import Path

TENANT_TOKEN_FILENAME = "tenant.json"


def home() -> Path:
    override = os.environ.get("SOSIE_HOME")
    return Path(override) if override else Path.home() / ".sosie"


def ensure_home() -> Path:
    path = home()
    path.mkdir(parents=True, exist_ok=True)
    path.chmod(0o700)
    return path


def tenant_token_path() -> Path:
    """A tenant's credential for a platform server, written 0600 by `sosie auth`.

    It has a file of its own, so storing it never overwrites anything else and nothing else
    overwrites it.
    """
    return home() / TENANT_TOKEN_FILENAME
